// Page renderers. Each builds DOM from the catalog into #app.
import { el, tone, initials, fromPrice, param, escapeHtml, icon, catIconName } from "./app.js";

const app = () => document.querySelector("#app");

// Add-to-cart (client-side store; loaded on demand).
function addToCartUI(productName, tier) {
  import("./cart.js").then((m) => m.addToCart(productName, tier || null, 1)).catch((e) => console.error(e));
}

// Map a category id to a tone index so a product's tile colour matches its family.
function catTone(catalog, categoryId) {
  const idx = (catalog.categories || []).findIndex((c) => c.id === categoryId);
  return tone(idx < 0 ? 0 : idx);
}

function smartGridClass(count) {
  if (count <= 1) return "grid grid-1";
  if (count === 2 || count === 4) return "grid grid-2";
  if (count === 5) return "grid grid-5-cards";
  return "grid grid-3";
}

function productCard(p, toneClass) {
  const price = fromPrice(p);
  return el("a", { href: `product.html?id=${p.id}`, class: "card product-card reveal" }, [
    el("div", { class: `pc-icon ${toneClass}` }, initials(p.name)),
    el("div", { class: "pc-cat" }, p.category),
    el("h3", {}, p.name),
    el("div", { class: "pc-sum" }, p.summary || p.tagline),
    el("div", { class: "pc-foot" }, [
      el("span", { class: "pc-price", html: `${price.label} <small>${price.sub}</small>` }),
      el("span", { class: "pc-view", html: `View ${icon("arrow")}` }),
    ]),
  ]);
}

// ---------------- Home ----------------
export function renderHome(catalog) {
  const c = catalog.company;
  const cats = catalog.categories || [];
  const stats = Object.entries(c.stats || {});

  // Hero visual: a glass "console" panel showing the app suite (5 families + live AI).
  const tiles = cats
    .slice(0, 5)
    .map(
      (cat, i) =>
        `<a href="products.html?cat=${encodeURIComponent(cat.id)}" class="app-tile"><span class="ic ${tone(i)}">${icon(
          catIconName(cat.id)
        )}</span><b>${escapeHtml(cat.name)}</b></a>`
    )
    .concat([
      `<a href="playground/hotline.html" class="app-tile"><span class="ic tone-5">${icon("bolt")}</span><b>Phone Hotline + AI</b></a>`,
    ])
    .join("");
  const listings = c.stats?.["Active Listings"] || "54.7M";
  const visitors = c.stats?.["Quarterly Visitors"] || "189.4M";

  const heroStats = stats
    .map(([k, v]) => `<div><div class="num">${escapeHtml(v)}</div><div class="lbl">${escapeHtml(k)}</div></div>`)
    .join("");

  app().append(
    el("section", {
      class: "hero",
      html: `<div class="container">
        <div class="hero-grid">
          <div>
            <span class="pill pill-brand">${icon("sparkle")} 88888-88888 Voice Heritage · AI Hub</span>
            <h1>Justdial Business &amp; <span class="grad-text">Voice AI Hub</span> — From Intent to Impact</h1>
            <p class="lead">${escapeHtml(
              c.mission ||
                "To provide fast, free, reliable, and comprehensive information to our users about local businesses and enable discovery and transactions for all products and services."
            )}</p>
            <div class="hero-actions">
              <a href="products.html" class="btn btn-primary">Explore MSME &amp; AI plans ${icon("arrow")}</a>
              <a href="playground/playground.html" class="btn btn-ghost">Voice LLM Workbench</a>
            </div>
            <div class="hero-trust"><span class="pill"><span class="dot"></span>157.1M+ Ratings &amp; Reviews</span> Trusted across ${escapeHtml(
              c.stats?.["Cities Serviced"] || "250+"
            )} cities &amp; 11,000+ pin codes · ${escapeHtml(c.stats?.["Paid Campaigns"] || "631,530")} paid campaigns</div>
            <div class="hero-stats">${heroStats}</div>
          </div>
          <div class="hero-visual">
            <div class="hero-panel">
              <div class="hero-panel-bar"><i></i><i></i><i></i><span>justdial.com · 88888-88888</span></div>
              <div class="app-grid">${tiles}</div>
            </div>
            <div class="hero-float float-a"><span class="ic tone-2">${icon(
              "mic"
            )}</span><div>88888-88888<small>Voice Heritage + AI</small></div></div>
            <div class="hero-float float-b"><span class="ic tone-0">${icon(
              "building"
            )}</span><div>${escapeHtml(listings)}<small>${escapeHtml(visitors)} quarterly visitors</small></div></div>
          </div>
        </div>
      </div>`,
    })
  );

  // Trust strip
  app().append(
    el("div", {
      class: "trust-strip",
      html: `<div class="container">
        <div class="trust-cap">Serving 189.4M quarterly visitors across 250+ cities &amp; 11,000+ pin codes</div>
        <div class="trust-logos">
          <span>Mumbai HQ</span><span>Delhi NCR</span><span>Bengaluru</span>
          <span>Pune</span><span>Hyderabad</span><span>Jaipur</span><span>Ahmedabad</span><span>Chennai</span>
        </div>
      </div>`,
    })
  );

  // Voice AI Spotlight strip
  app().append(
    el("section", {
      class: "jd-spotlight",
      html: `<div class="container">
        <div class="jd-spot-head">
          <div>
            <div class="eyebrow">Voice AI Spotlight</div>
            <h2 style="margin:.35rem 0 0">Built on 88888-88888 voice heritage, powered by modern Voice AI</h2>
          </div>
          <a href="playground/playground.html" class="btn btn-primary">Inspect Voice LLM Workbench ${icon("arrow")}</a>
        </div>
        <div class="jd-spot-grid">
          <div class="jd-spot-card">
            <span class="tag-pill">Smart Assist</span>
            <h3>24/7 Multilingual Voice Agent</h3>
            <p>Low-latency AI voice receptionist answering customer calls, qualifying leads, sharing quotes, and booking callbacks across Indian languages.</p>
          </div>
          <div class="jd-spot-card">
            <span class="tag-pill">Support Phase 3</span>
            <h3>24/7 Inbound Phone AI &amp; Instant KYC</h3>
            <p>Evolution from AI ticket bot and chat deflection to 24/7 inbound Voice AI phone support, paired with 600/day WhatsApp Instant KYC onboarding.</p>
          </div>
          <div class="jd-spot-card">
            <span class="tag-pill">JD Genie</span>
            <h3>Verified Local Quote Concierge</h3>
            <p>Instant verified quote ranges across trending categories—Pune solar, Mumbai spine care, NCR AC repair, Bengaluru coworking, Jaipur bridal &amp; Ahmedabad travel.</p>
          </div>
        </div>
      </div>`,
    })
  );

  // Why Justdial (bento: 2+1 top row, 1+1+1 bottom row -> 100% filled grid)
  const features = [
    ["puzzle", "6-in-1 JD Sixer Pack", "Unite Parallel Calling, Leads Dashboard, CRM Tools, AI Review Management, Business Dashboard, and Competition Trends in one MSME suite.", true],
    ["mic", "88888-88888 Voice Heritage", "Three decades of voice-assisted local discovery upgraded with Smart Assist, outbound data verification, and CSAT voice workflows."],
    ["shield", "Instant KYC & JD Trust", "600/day WhatsApp signboard & visiting-card OCR onboarding with PAN, Passport, DL, and Voter ID verification plus Kona Site Defender."],
    ["globe", "55:45 Metro + Tier II/III Reach", "Balanced pan-India presence across 250+ cities, 11 branches, and 11,000+ pin codes with regional language voice support."],
    ["bolt", "AI-Qualified High-Intent Leads", "28% of leads pre-qualified via WhatsApp, Conversational RFQs, and AI voice calls—plus an MCP server for external AI engines."],
  ];
  const bento = el("div", { class: "bento" });
  features.forEach(([ic, title, body, wide], i) => {
    bento.append(
      el("div", {
        class: `feature reveal ${wide ? "wide" : ""}`,
        html: `<div class="ic ${tone(i)}">${icon(ic)}</div><h3>${title}</h3><p>${body}</p>`,
      })
    );
  });
  app().append(
    el("section", { class: "section" }, [
      el("div", { class: "container" }, [
        el("div", { class: "section-head center reveal" }, [
          el("div", { class: "eyebrow" }, "Why Justdial"),
          el("h2", {}, "India's local discovery & MSME digital growth engine"),
          el("p", {}, "From free verified business listings to autonomous 24/7 Voice AI and JD Pay commerce, every tool works together."),
        ]),
        bento,
      ]),
    ])
  );

  // Product families (5 balanced columns on desktop, 3+2 on tablet)
  const catGrid = el("div", { class: "grid grid-5" });
  cats.forEach((cat, i) => {
    const count = catalog.products.filter((p) => p.categoryId === cat.id).length;
    catGrid.append(
      el("a", { href: `products.html?cat=${cat.id}`, class: "card cat-card reveal" }, [
        el("div", { class: `ic ${tone(i)}`, html: icon(catIconName(cat.id)) }),
        el("h3", {}, cat.name),
        el("div", { class: "muted" }, `${count} packages`),
        el("span", { class: "arrow", html: `Browse ${icon("arrow")}` }),
      ])
    );
  });
  app().append(
    el("section", { class: "section section-soft" }, [
      el("div", { class: "container" }, [
        el("div", { class: "section-head reveal" }, [
          el("div", { class: "eyebrow" }, "Product families"),
          el("h2", {}, "Everything your team needs, under one roof"),
        ]),
        catGrid,
      ]),
    ])
  );

  // Featured products
  const featGrid = el("div", { class: "grid grid-3" });
  catalog.products.slice(0, 6).forEach((p) => featGrid.append(productCard(p, catTone(catalog, p.categoryId))));
  app().append(
    el("section", { class: "section" }, [
      el("div", { class: "container" }, [
        el("div", { class: "section-head reveal" }, [
          el("div", { class: "eyebrow" }, "Popular packages"),
          el("h2", {}, "Start with a flagship, add more anytime"),
        ]),
        featGrid,
        el("div", {
          class: "center reveal",
          html: `<a href="products.html" class="btn btn-ghost" style="margin-top:1.8rem">View all ${catalog.products.length} products ${icon(
            "arrow"
          )}</a>`,
        }),
      ]),
    ])
  );

  // CTA band
  app().append(
    el("section", { class: "section" }, [
      el("div", { class: "container" }, [
        el("div", {
          class: "cta-band reveal",
          html: `<div class="eyebrow">₹0 Forever Free Listing</div>
            <h2>Ready to bring your business onto ${escapeHtml(c.name)}?</h2>
            <p>Start with a JD Verified Free Listing in minutes, or combine JD Sixer Pack, Smart Assist Voice AI, and JD Omni whenever you're ready to scale.</p>
            <div style="display:flex;gap:.8rem;justify-content:center;flex-wrap:wrap">
              <a href="products.html" class="btn btn-light">Explore products ${icon("arrow")}</a>
              <a href="pricing.html" class="btn btn-light">See plans and pricing</a>
            </div>`,
        }),
      ]),
    ])
  );
}

// ---------------- Products listing ----------------
export function renderProducts(catalog) {
  const activeCat = param("cat") || "all";

  app().append(
    el("section", { class: "hero hero-sub" }, [
      el("div", { class: "container" }, [
        el("div", { class: "eyebrow" }, "MSME & Voice AI Catalog"),
        el("h1", {}, `All ${catalog.products.length} Justdial packages & AI tools`),
        el("p", { class: "lead" }, "Browse Justdial's 5 MSME & Voice AI categories—from verified free listings and JD Sixer Pack to Smart Assist, JD Omni storefronts, and JD Mart B2B."),
      ]),
    ])
  );

  app().append(
    el("section", { class: "section" }, [
      el("div", { class: "container" }, [
        el("div", { class: "chips", id: "chips" }),
        el("div", { class: "grid grid-3", id: "pgrid" }),
      ]),
    ])
  );

  const chips = document.querySelector("#chips");
  const grid = document.querySelector("#pgrid");

  const makeChip = (id, label, iconName) =>
    el("button", {
      class: `chip ${id === activeCat ? "active" : ""}`,
      html: `${iconName ? icon(iconName) : ""}${escapeHtml(label)}`,
      onclick: () => {
        location.href = id === "all" ? "products.html" : `products.html?cat=${id}`;
      },
    });

  chips.append(makeChip("all", `All (${catalog.products.length})`));
  (catalog.categories || []).forEach((cat) => {
    const n = catalog.products.filter((p) => p.categoryId === cat.id).length;
    chips.append(makeChip(cat.id, `${cat.name} (${n})`, catIconName(cat.id)));
  });

  const list =
    activeCat === "all"
      ? catalog.products
      : catalog.products.filter((p) => p.categoryId === activeCat);
  grid.className = smartGridClass(list.length);
  list.forEach((p) => grid.append(productCard(p, catTone(catalog, p.categoryId))));
}

// ---------------- Product detail ----------------
export function renderProductDetail(catalog) {
  const id = param("id");
  const p = catalog.products.find((x) => x.id === id);
  if (!p) {
    app().innerHTML = `<div class="container loading"><h2>Product not found</h2><p><a href="products.html">Back to all products</a></p></div>`;
    return;
  }
  document.title = `${p.name} · Justdial`;
  const toneClass = catTone(catalog, p.categoryId);

  app().append(
    el("section", { class: "detail-hero" }, [
      el("div", { class: "container" }, [
        el("div", {
          class: "crumbs",
          html: `<a href="products.html">Products</a> / <a href="products.html?cat=${p.categoryId}">${escapeHtml(
            p.category
          )}</a> / ${escapeHtml(p.name)}`,
        }),
        el("div", { class: "detail-head" }, [
          el("div", { class: `pc-icon ${toneClass}` }, initials(p.name)),
          el("div", {}, [
            el("h1", { style: "margin-bottom:.3rem;font-size:clamp(2rem,4vw,2.8rem)" }, p.name),
            el("p", { class: "lead", style: "font-size:1.15rem;margin:0;color:var(--slate)" }, p.tagline),
          ]),
        ]),
      ]),
    ])
  );

  // Body grid: left = description/features/specs/faqs, right = sticky tiers summary
  const left = el("div", {});
  left.append(el("p", { class: "lead", style: "color:var(--slate);font-size:1.08rem" }, p.summary));
  (p.description || "").split(/\n+/).filter(Boolean).forEach((para) => left.append(el("p", {}, para)));

  left.append(el("h3", { style: "margin-top:1.8rem" }, "Key features"));
  const fl = el("ul", { class: "feature-list" });
  (p.keyFeatures || []).forEach((f) => fl.append(el("li", {}, f)));
  left.append(fl);

  if (p.integrations?.length) {
    left.append(el("h3", { style: "margin-top:1.8rem" }, "Integrations"));
    const tags = el("div", { class: "tag-row" });
    p.integrations.forEach((it) => tags.append(el("span", { class: "tag" }, it)));
    left.append(tags);
  }

  left.append(el("h3", { style: "margin-top:1.8rem" }, "Specifications"));
  const tbl = el("table", { class: "spec-table" });
  Object.entries(p.specs || {}).forEach(([k, v]) =>
    tbl.append(el("tr", {}, [el("td", {}, k), el("td", {}, String(v))]))
  );
  left.append(tbl);

  if (p.faqs?.length) {
    left.append(el("h3", { style: "margin-top:1.8rem" }, "Frequently asked"));
    p.faqs.forEach((f) =>
      left.append(
        el("details", { class: "faq" }, [el("summary", {}, f.q), el("div", { class: "faq-body" }, f.a)])
      )
    );
  }

  // Right: pricing quick view
  const side = el("div", { class: "card side-card" });
  const price = fromPrice(p);
  side.append(el("div", { class: "muted", html: "Starting at" }));
  side.append(
    el("div", { style: "margin:.2rem 0 .1rem", html: `<span class="price-big">${price.label}</span> <span class="muted">${price.sub}</span>` })
  );
  side.append(el("p", { class: "muted", style: "font-size:.88rem;margin-top:.4rem" }, "Prepaid annual billing saves 20% upfront. Prices in INR (₹) excluding GST."));
  side.append(
    el("button", { class: "btn btn-primary btn-block", style: "margin:.8rem 0 .5rem", onclick: () => addToCartUI(p.name) }, "Add to cart")
  );
  side.append(el("a", { href: "#pricing", class: "btn btn-ghost btn-block" }, "Compare plans"));
  if (p.addOns?.length) {
    side.append(el("div", { class: "t-limits", style: "margin-top:1.2rem", html: "<strong>Add-ons</strong>" }));
    p.addOns.forEach((a) =>
      side.append(el("div", { class: "muted", style: "font-size:.85rem;margin-top:.45rem" }, `${a.name}: ${a.price}`))
    );
  }

  app().append(el("section", {}, [el("div", { class: "container detail-grid" }, [left, side])]));

  // Full pricing tiers
  app().append(
    el("section", { class: "section section-soft", id: "pricing" }, [
      el("div", { class: "container" }, [
        el("div", { class: "section-head" }, [
          el("div", { class: "eyebrow" }, "Pricing"),
          el("h2", {}, `${p.name} plans`),
        ]),
        tiersGrid(p.tiers || [], p.name),
        catalog.policies?.refund
          ? el("p", { class: "muted center", style: "margin-top:1.6rem" }, "Prepaid plans include a 7-day billing discrepancy review policy via the Merchant Portal or your relationship manager.")
          : null,
      ]),
    ])
  );

  app().append(relatedSection(catalog, p));
}

function tiersGrid(tiers, productName = null) {
  const countClass = `tiers-${Math.min(Math.max(tiers.length || 1, 1), 4)}`;
  const grid = el("div", { class: `tiers ${countClass}` });
  tiers.forEach((t, idx) => {
    const isCustom = t.custom || t.priceMonthly == null;
    const featured = /pro/i.test(t.name) || (tiers.length === 2 && idx === 1 && !isCustom);
    const priceHtml = isCustom
      ? `Custom`
      : t.priceAnnualMonthly === 0 || t.priceMonthly === 0
      ? `₹0`
      : `₹${Number(t.priceAnnualMonthly ?? t.priceMonthly).toLocaleString("en-IN")}<small> ${t.unit || "/mo"}</small>`;
    const lims = Object.entries(t.limits || {})
      .map(([k, v]) => `${k}: ${v}`)
      .join(" · ");
    grid.append(
      el("div", { class: `tier ${featured ? "featured" : ""}` }, [
        featured ? el("div", { class: "badge-pop" }, "Most popular") : null,
        el("div", { class: "t-name" }, t.name),
        el("div", { class: "t-price", html: priceHtml }),
        el("div", { class: "t-unit" }, isCustom ? "Contact sales" : t.priceMonthly === 0 ? "Free forever" : "billed annually"),
        el("ul", {}, (t.highlights || []).map((h) => el("li", {}, h))),
        lims ? el("div", { class: "t-limits" }, lims) : null,
        tierAction(t, featured, isCustom, productName),
      ])
    );
  });
  return grid;
}

// The tier call-to-action: paid tiers add to the cart; free/custom keep their label.
function tierAction(t, featured, isCustom, productName) {
  const cls = `btn ${featured ? "btn-primary" : "btn-ghost"} btn-block`;
  const isFree = t.priceMonthly === 0;
  if (productName && !isCustom && !isFree) {
    return el("button", { class: cls, onclick: () => addToCartUI(productName, t.name) }, "Add to cart");
  }
  return el("a", { href: isCustom ? "support.html" : "#", class: cls }, isCustom ? "Contact sales" : "Start free");
}

function relatedSection(catalog, p) {
  const related = catalog.products.filter((x) => x.categoryId === p.categoryId && x.id !== p.id);
  if (!related.length) return el("span");
  const grid = el("div", { class: smartGridClass(related.length) });
  related.forEach((r) => grid.append(productCard(r, catTone(catalog, r.categoryId))));
  return el("section", { class: "section" }, [
    el("div", { class: "container" }, [
      el("div", { class: "section-head" }, [el("h2", {}, `More in ${p.category}`)]),
      grid,
    ]),
  ]);
}

// ---------------- Pricing overview ----------------
export function renderPricing(catalog) {
  const pol = catalog.policies || {};
  app().append(
    el("section", { class: "hero hero-sub" }, [
      el("div", { class: "container" }, [
        el("div", { class: "eyebrow" }, "Prepaid MSME Pricing"),
        el("h1", {}, "Monthly vs. Annual (20% Upfront Savings)"),
        el("p", { class: "lead" }, "Justdial operates a prepaid advance subscription model across discovery packs, JD Sixer Pack, Smart Assist Voice AI, JD Omni, and JD Mart B2B. Annual plans save 20% upfront; quotes vary by city tier, pin code, and category."),
      ]),
    ])
  );

  const sample = catalog.products.find((p) => p.id === "jd-sixer-pack") || catalog.products.find((p) => (p.tiers || []).length > 1) || catalog.products[0];
  if (sample) {
    app().append(
      el("section", { class: "section" }, [
        el("div", { class: "container" }, [
          el("div", { class: "section-head center reveal" }, [
            el("h2", {}, `Featured prepaid plans (${sample.name})`),
            el("p", { class: "muted" }, "Annual-equivalent monthly rates with 20% upfront savings vs. month-to-month billing."),
          ]),
          tiersGrid(sample.tiers || [], sample.name),
        ]),
      ])
    );
  }

  // Per-product starting prices, grouped by category (gap-free grid sizing + consistent cards)
  const wrap = el("div", { class: "container" });
  (catalog.categories || []).forEach((cat) => {
    const items = catalog.products.filter((p) => p.categoryId === cat.id);
    if (!items.length) return;
    const grid = el("div", { class: smartGridClass(items.length) });
    items.forEach((p) => {
      const price = fromPrice(p);
      grid.append(
        el("a", { href: `product.html?id=${p.id}#pricing`, class: "card product-card reveal" }, [
          el("div", { class: `pc-icon ${catTone(catalog, p.categoryId)}` }, initials(p.name)),
          el("div", { class: "pc-cat" }, p.category),
          el("h3", {}, p.name),
          el("div", { class: "pc-sum" }, p.tagline),
          el("div", { class: "pc-foot" }, [
            el("span", { class: "pc-price", html: `from <strong>${price.label}</strong> <small>${price.sub}</small>` }),
            el("span", { class: "pc-view", html: `Plans ${icon("arrow")}` }),
          ]),
        ])
      );
    });
    wrap.append(
      el("div", { class: "pricing-cat-head" }, [
        el("h3", {}, cat.name),
        el("span", {}, `${items.length} packages`),
      ]),
      grid
    );
  });
  app().append(el("section", { class: "section section-soft" }, [wrap]));

  // Billing and guarantee notes
  app().append(
    el("section", { class: "section" }, [
      el("div", { class: "container grid grid-2" }, [
        policyBlock("card", "Prepaid billing & GST", pol.billing),
        policyBlock("refresh", "Prepaid refund & dispute policy", pol.refund),
      ]),
    ])
  );
}

function policyBlock(iconName, title, body, toneClass = "tone-0") {
  return el("div", { class: "policy-block reveal" }, [
    el("h3", {}, [el("span", { class: `ic ${toneClass}`, html: icon(iconName) }), title]),
    el("p", { class: "muted" }, body || "Details available on request."),
  ]);
}

// ---------------- Support / policies ----------------
export function renderSupport(catalog) {
  const pol = catalog.policies || {};
  const c = catalog.company;
  app().append(
    el("section", { class: "hero hero-sub" }, [
      el("div", { class: "container" }, [
        el("div", { class: "eyebrow" }, "Support, KYC & Trust"),
        el("h1", {}, "3-Phase AI Support, Instant KYC & JD Trust"),
        el("p", { class: "lead" }, "Explore Justdial's 3-Phase AI Support Roadmap (Ticket Bot -> Chat Deflection -> 24/7 Voice AI), Instant KYC onboarding, JD Verified & JD Trust badges, and prepaid terms."),
      ]),
    ])
  );

  // 3-Phase AI Support Roadmap + Instant KYC & Trust highlights
  app().append(
    el("section", { class: "section section-soft" }, [
      el("div", { class: "container" }, [
        el("div", { class: "section-head reveal" }, [
          el("div", { class: "eyebrow" }, "FY 2025–26 Operations"),
          el("h2", {}, "3-Phase AI Support Roadmap & Instant KYC"),
        ]),
        el("div", { class: "jd-spot-grid" }, [
          el("div", { class: "jd-spot-card" }, [
            el("span", { class: "tag-pill" }, "Phase 1 -> Phase 2 -> Phase 3"),
            el("h3", {}, "24/7 Voice AI Phone Support"),
            el("p", {}, "Phase 1 AI ticket bot (email, Genio & portal) -> Phase 2 conversational chat deflection & closure QA -> Phase 3 24/7 inbound Voice AI phone support."),
          ]),
          el("div", { class: "jd-spot-card" }, [
            el("span", { class: "tag-pill" }, "600 / Day Onboarding"),
            el("h3", {}, "Instant KYC & WhatsApp OCR"),
            el("p", {}, "Automated WhatsApp chatbot extracts business name, phone, and GST from signboard & visiting-card photos, verifying PAN, Passport, Driving Licence, or Voter ID."),
          ]),
          el("div", { class: "jd-spot-card" }, [
            el("span", { class: "tag-pill" }, "157.1M+ Reviews"),
            el("h3", {}, "JD Verified & JD Trust Badges"),
            el("p", {}, "Authenticated 5-point ratings (logged-in users only) with image uploads, Smart Tag prompts, fraud monitoring, and cross-platform review validation."),
          ]),
        ]),
      ]),
    ])
  );

  const blocks = [
    ["refresh", "Refund policy", pol.refund],
    ["flask", "Free trial", pol.freeTrial],
    ["card", "Billing and payments", pol.billing],
    ["clock", "Cancellation", pol.cancellation],
    ["bolt", "Service-level agreement (SLA)", pol.sla],
    ["shield", "Security and compliance", pol.security],
    ["globe", "Data residency", pol.dataResidency],
    ["chat", "Support channels", pol.support],
  ].filter(([, , body]) => body);

  const grid = el("div", { class: "grid grid-2" });
  blocks.forEach(([ic, title, body], i) => grid.append(policyBlock(ic, title, body, tone(i))));
  app().append(el("section", { class: "section" }, [el("div", { class: "container" }, [grid])]));

  // Aggregated FAQs from products
  const faqs = [];
  catalog.products.forEach((p) => (p.faqs || []).forEach((f) => faqs.push({ ...f, product: p.name })));
  const refundFaqs = faqs.filter((f) => /refund|trial|cancel|cost|price/i.test(f.q)).slice(0, 10);
  if (refundFaqs.length) {
    const list = el("div", {});
    refundFaqs.forEach((f) =>
      list.append(el("details", { class: "faq" }, [el("summary", {}, f.q), el("div", { class: "faq-body" }, f.a)]))
    );
    app().append(
      el("section", { class: "section section-soft" }, [
        el("div", { class: "container" }, [
          el("div", { class: "section-head" }, [el("h2", {}, "Frequently asked questions")]),
          list,
        ]),
      ])
    );
  }

  // Contact & 24/7 Voice AI Hotline band
  app().append(
    el("section", { class: "section" }, [
      el("div", { class: "container" }, [
        el("div", {
          class: "cta-band reveal",
          html: `<h2>Still need help?</h2>
            <p>Sales: ${escapeHtml(c.contact?.sales || "")} &middot; Support: ${escapeHtml(
            c.contact?.support || ""
          )} &middot; ${escapeHtml(c.contact?.phone || "")}</p>
            <p style="margin-top:8px;opacity:.92"><strong>24/7 Voice AI Hotline (Vobiz India):</strong> +91 8064264631 &middot; Instant callback or phone walkthrough (Caller PIN shown in Phone Hotline)</p>
            <div style="display:flex;gap:12px;justify-content:center;flex-wrap:wrap;margin-top:16px">
              <a href="playground/hotline.html" class="btn btn-light">Call me now / Phone Hotline ${icon("arrow")}</a>
              <a href="products.html" class="btn btn-light">Browse products ${icon("arrow")}</a>
            </div>`,
        }),
      ]),
    ])
  );
}

// ---------------- About ----------------
export function renderAbout(catalog) {
  const c = catalog.company;
  const stats = Object.entries(c.stats || {})
    .map(([k, v]) => `<div><div class="num">${escapeHtml(v)}</div><div class="lbl">${escapeHtml(k)}</div></div>`)
    .join("");
  app().append(
    el("section", { class: "hero hero-sub" }, [
      el("div", { class: "container" }, [
        el("div", { class: "eyebrow" }, `About ${escapeHtml(c.name)} · Since ${escapeHtml(c.founded || "1993")}`),
        el("h1", {}, c.tagline || c.name),
        el("p", { class: "lead" }, c.about || ""),
        el("div", { class: "hero-stats", html: stats }),
      ]),
    ])
  );
  app().append(
    el("section", { class: "section" }, [
      el("div", { class: "container grid grid-2" }, [
        policyBlock("target", "Our mission", c.mission || "", "tone-0"),
        policyBlock("building", "National footprint", `${c.hq || "Mumbai, Maharashtra"}. Founded ${c.founded || "1993"} · 11 branches · 55:45 Metro vs. Tier II/III split across 11,000+ pin codes.`, "tone-1"),
      ]),
    ])
  );
  app().append(
    el("section", { class: "section section-soft" }, [
      el("div", { class: "container" }, [
        el("div", { class: "section-head reveal" }, [
          el("div", { class: "eyebrow" }, "AI Transformation"),
          el("h2", {}, "From 88888-88888 voice hotline to autonomous AI"),
          el("p", {}, "How Justdial pairs 30+ years of verified local commerce with Ask Anything, JD Sixer Pack, Smart Assist, JD Genie, and the Justdial MCP Server."),
        ]),
        el("div", { class: "jd-spot-grid" }, [
          el("div", { class: "jd-spot-card" }, [
            el("span", { class: "tag-pill" }, "Discovery"),
            el("h3", {}, "Ask Anything & JD Genie"),
            el("p", {}, "Conversational discovery and verified quote concierge across 189.4M quarterly visitors and 157.1M+ authenticated ratings & reviews."),
          ]),
          el("div", { class: "jd-spot-card" }, [
            el("span", { class: "tag-pill" }, "MSME Growth"),
            el("h3", {}, "JD Sixer Pack & Smart Assist"),
            el("p", {}, "6-in-1 merchant suite (Parallel Calling, Leads, CRM, AI Reviews, Business Dashboard, Competition Trends) plus 24/7 multilingual Voice AI."),
          ]),
          el("div", { class: "jd-spot-card" }, [
            el("span", { class: "tag-pill" }, "Open Ecosystem"),
            el("h3", {}, "AI Lead Ops & MCP Server"),
            el("p", {}, "28% of leads AI-qualified via WhatsApp, Conversational RFQs & AI voice calls, plus an official MCP server for external AI engines."),
          ]),
        ]),
      ]),
    ])
  );
  // category overview (5 balanced columns matching Home)
  const grid = el("div", { class: "grid grid-5" });
  (catalog.categories || []).forEach((cat, i) => {
    const n = catalog.products.filter((p) => p.categoryId === cat.id).length;
    grid.append(
      el("a", { href: `products.html?cat=${cat.id}`, class: "card cat-card reveal" }, [
        el("div", { class: `ic ${tone(i)}`, html: icon(catIconName(cat.id)) }),
        el("h3", {}, cat.name),
        el("div", { class: "muted" }, `${n} packages`),
        el("span", { class: "arrow", html: `Browse ${icon("arrow")}` }),
      ])
    );
  });
  app().append(
    el("section", { class: "section" }, [
      el("div", { class: "container" }, [
        el("div", { class: "section-head reveal" }, [
          el("h2", {}, `${catalog.products.length} packages across ${catalog.categories.length} families`),
        ]),
        grid,
      ]),
    ])
  );
}
