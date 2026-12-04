# Justdial Business & Voice AI Hub (Static Frontend)

Static storefront and embedded Voice AI widget (`assets/widget.js`) for **Justdial Business & Voice AI Hub**, driven by `data/catalog.json` (18 Justdial MSME & Voice AI packages across 5 categories, in INR `₹`).

## Structure

```text
justdial-voice-hub/
├── index.html        # Home (mission, FY26 scale stats, Voice AI Spotlight, embedded widget)
├── products.html     # Filterable MSME & AI catalog (?cat=<id>)
├── product.html      # Package detail + tiers + add-to-cart (?id=<slug>)
├── pricing.html      # Monthly vs. Annual (20% upfront savings) benchmark tiers
├── support.html      # 3-Phase AI Support Roadmap, Instant KYC & JD Trust policies
├── about.html        # Justdial 30+ year journey & AI transformation
├── playground        # Symlink -> ../playground (Workbench, Live Voice, RAG Explorer)
├── assets/
│   ├── styles.css    # Justdial Orange (#FF6B00 / #E85D04) & Deep Trust Blue (#0A4DA2) theme
│   ├── app.js        # Catalog loader, shared nav/footer, ₹ formatting, category SVG icons
│   ├── render.js     # Page renderers
│   ├── cart.js       # Client-side cart drawer synced with widget tool actions
│   ├── widget.js     # "Ask Justdial Voice AI" chat + voice VAD/barge-in widget
│   └── favicon.svg   # JD badge
└── data/
    └── catalog.json  # Single source of truth (kept identical to ../backend/data/catalog.json)
```

## Run locally

From the repository root:

```bash
python3 serve_nocache.py 8200 justdial-voice-hub
# Open http://localhost:8200/
```
