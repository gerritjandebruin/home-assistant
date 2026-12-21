// Paneel "Mysteryshops" in de zijbalk (packages/mysteryshops.yaml).
// Bronnen: takenlijst todo.mysteryshops (opdrachten uit de mails van de bureaus en de
// Secret View-shops waarover al een melding ging; afgevinkt = verborgen), de sensor
// sensor.secret_view_opdrachten (alle open Secret View-opdrachten) en de filters in het
// item "Filters" van todo.mysteryshop_filters. De uurlijkse controle van Claude vult de
// takenlijst en stuurt de meldingen; dit paneel leest alleen en bewaart verbergen en filters.
const LIJST = "todo.mysteryshops";
const FILTERS = "todo.mysteryshop_filters";
const SV = "sensor.secret_view_opdrachten";

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
// Google Maps-zoeklink: klant + adres + plaats (bij een kale "Utrecht" als adres helpt de klantnaam).
const kaart = (s) => "https://www.google.com/maps/search/?api=1&query=" + encodeURIComponent([s.klant, s.adres, s.plaats].filter(Boolean).join(", "));
const okUrl = (u) => typeof u === "string" && u.startsWith("https://");
const isoDag = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
const plusDagen = (n) => { const d = new Date(); d.setDate(d.getDate() + n); return isoDag(d); };
// Periode [begin, eind] voor de datumknoppen; "deze week" = vandaag en de 6 dagen erna.
const periode = (w) => w === "vandaag" ? [plusDagen(0), plusDagen(0)] : w === "morgen" ? [plusDagen(1), plusDagen(1)]
  : w === "week" ? [plusDagen(0), plusDagen(6)] : null;
const vandaag = () => { const d = new Date(); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`; };
const dm = (d) => { if (!d) return ""; const [, m, dd] = String(d).slice(0, 10).split("-"); return `${+dd}-${+m}`; };
const lijstje = (t) => String(t || "").split(/[,\n]/).map((x) => x.trim()).filter(Boolean);

function leesBeschrijving(t) {
  const o = {};
  for (const r of String(t || "").split("\n")) {
    const i = r.indexOf(":");
    if (i > 0) o[r.slice(0, i).trim().toLowerCase()] = r.slice(i + 1).trim();
  }
  return o;
}

class MysteryshopsPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this.view = "pas"; this.wanneer = ""; this.bureau = ""; this.klant = ""; this.q = "";
    this.items = []; this.filters = null; this.filterItem = null; this.svKey = null; this.busy = false;
  }

  set hass(h) {
    const eerste = !this._hass;
    this._hass = h;
    if (eerste) { this.bouw(); this.laad(); this.timer = setInterval(() => this.laad(), 60000); return; }
    // Tijdens een herstart: opnieuw laden zodra Home Assistant weer draait.
    const st = h.config && h.config.state;
    if (st !== this.haState) { this.haState = st; if (st === "RUNNING" && this.wacht) { this.laad(); return; } }
    const sv = h.states[SV];
    const key = sv ? sv.last_updated : null;
    const lijst = h.states[LIJST]; const lk = lijst ? lijst.last_updated : null;
    if (key !== this.svKey || lk !== this.lijstKey) { this.svKey = key; this.lijstKey = lk; this.laad(); }
  }
  set narrow(n) { this._narrow = n; }
  disconnectedCallback() { clearInterval(this.timer); clearTimeout(this.retry); }

  // Home Assistant is (nog) niet klaar: placeholder tonen en over 5 seconden opnieuw proberen.
  wachtEven() {
    this.wacht = true;
    clearTimeout(this.retry);
    this.retry = setTimeout(() => this.laad(), 5000);
  }

  async laad() {
    if (!this._hass || this.busy) return;
    const st = this._hass.config && this._hass.config.state;
    if (st && st !== "RUNNING") { this.wachtEven(); this.render(); return; }
    this.busy = true;
    try {
      const [a, f] = await Promise.all([
        this._hass.callWS({ type: "todo/item/list", entity_id: LIJST }),
        this._hass.callWS({ type: "todo/item/list", entity_id: FILTERS }),
      ]);
      this.items = a.items || [];
      this.filterItem = (f.items || []).find((i) => i.summary === "Filters") || null;
      const st = (f.items || []).find((i) => i.summary === "Status");
      this.laatsteRun = leesBeschrijving(st && st.description).laatsterun || "";
      const fd = leesBeschrijving(this.filterItem && this.filterItem.description);
      this.filters = { plaatsen: lijstje(fd.plaatsen), wel: lijstje(fd.wel), niet: lijstje(fd.niet), min: +fd.min || 0 };
      if (!this.vulde) { this.vulFilters(); this.vulde = true; }
      this.fout = ""; this.wacht = false; this.geladen = true; this.pogingen = 0; clearTimeout(this.retry);
    } catch (e) {
      // Tijdens het opstarten kent HA de takenlijsten nog niet ("Unknown command" e.d.).
      this.pogingen = (this.pogingen || 0) + 1; this.laatsteFout = e.message || String(e);
      this.wachtEven();
    }
    this.busy = false;
    this.render();
  }

  shops() {
    const uit = new Map();
    for (const it of this.items) {
      const d = leesBeschrijving(it.description);
      const id = d.id || it.uid;
      uit.set(id, { id, uid: it.uid, bureau: d.bureau || "", klant: d.klant || it.summary, plaats: d.plaats || "", adres: d.adres || "",
        soort: d.soort || "", vergoeding: d.vergoeding || "", deadline: it.due || d.deadline || "", link: d.link || "", mail: d.mail || "",
        ontvangen: d.ontvangen || "", verborgen: it.status === "completed" });
    }
    const sv = this._hass.states[SV];
    for (const o of (sv && sv.attributes.opdrachten) || []) {
      const id = "sv-" + o.id;
      const bekend = uit.get(id);
      uit.set(id, { id, uid: bekend && bekend.uid, bureau: "Secret View", klant: o.merk || "", plaats: o.plaats || "", adres: o.locatie || "",
        soort: o.titel || "", vergoeding: o.vergoeding != null ? `€ ${String(o.vergoeding).replace(".", ",")}` : "", deadline: o.tot || "",
        link: o.url || "", mail: "", verborgen: !!(bekend && bekend.verborgen), van: o.van || "" });
    }
    const f = this.filters || { plaatsen: [], wel: [], niet: [], min: 0 };
    const heeft = (txt, woorden) => { const t = ` ${String(txt).toLowerCase()} `; return woorden.find((w) => t.includes(w.toLowerCase())); };
    for (const s of uit.values()) {
      const plaats = heeft(`${s.plaats} ${s.adres}`, f.plaatsen);
      const niet = heeft(`${s.klant} ${s.soort}`, f.niet);
      const wel = heeft(`${s.klant} ${s.soort}`, f.wel);
      const bedrag = parseFloat(String(s.vergoeding).replace(/[^\d,.]/g, "").replace(",", "."));
      const genoeg = !f.min || isNaN(bedrag) || bedrag >= f.min;
      s.past = !!plaats && !niet && genoeg;
      s.wel = wel;
      s.reden = niet ? `bevat "${niet}"` : !plaats ? "plaats niet in je lijst" : !genoeg ? "vergoeding te laag" : wel ? `${plaats}, ${wel}` : plaats;
    }
    return [...uit.values()];
  }

  bouw() {
    this.shadowRoot.innerHTML = `<style>
:host{display:block;background:var(--primary-background-color);color:var(--primary-text-color);min-height:100%;font-family:var(--paper-font-body1_-_font-family,Roboto,sans-serif)}
*{box-sizing:border-box;min-width:0}
header{background:var(--app-header-background-color,var(--primary-color));color:var(--app-header-text-color,#fff);padding:12px 16px 18px}
.top{display:flex;align-items:center;gap:8px;min-height:40px}
.top h1{font-size:22px;font-weight:500;margin:0}
.figs{display:flex;flex-wrap:wrap;gap:8px 28px;margin-top:10px}
.figs b{display:block;font-size:30px;line-height:1.1}
.acties{display:flex;flex-wrap:wrap;align-items:center;gap:8px 14px;margin-top:12px}
.acties button{background:transparent;color:inherit;border-color:currentColor}
:host(.wacht) .acties{display:none}
main{max-width:1240px;margin:0 auto;padding:0 16px 40px}
nav,.chips{display:flex;flex-wrap:wrap;gap:8px;padding:12px 0 0}
button,.btn{font:500 14px inherit;font-family:inherit;min-height:40px;padding:0 14px;border-radius:20px;border:1px solid var(--divider-color);background:var(--card-background-color);color:var(--primary-text-color);cursor:pointer;text-decoration:none;display:inline-flex;align-items:center}
button[aria-pressed=true]{background:var(--primary-color);color:var(--text-primary-color,#fff);border-color:var(--primary-color)}
.chips button{min-height:34px;font-size:13px;padding:0 12px}
input[type=search],textarea,input[type=number]{font:16px inherit;font-family:inherit;padding:8px 12px;border-radius:10px;border:1px solid var(--divider-color);background:var(--card-background-color);color:var(--primary-text-color)}
input[type=search]{flex:1 1 200px;min-height:40px;border-radius:20px}
#list{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,290px),1fr));gap:12px;padding:14px 0}
.shop{background:var(--card-background-color);border:1px solid var(--divider-color);border-radius:12px;padding:14px;display:flex;flex-direction:column;gap:4px}
.shop.past{border-color:var(--accent-color,#ff9800);box-shadow:inset 0 0 0 1px var(--accent-color,#ff9800)}
.shop.old{opacity:.6}
.shop h3{font-size:20px;margin:2px 0;font-weight:500}
.meta{color:var(--secondary-text-color);font-size:14px}
.tag{display:inline-block;font-size:12px;font-weight:500;padding:2px 9px;border-radius:10px;background:var(--divider-color);margin-right:6px}
.tag.m{background:var(--accent-color,#ff9800);color:#000}
.row{display:flex;flex-wrap:wrap;gap:8px;margin-top:auto;padding-top:8px}
.row .btn,.row button{min-height:36px;font-size:13px}
.adres{display:block;color:var(--primary-color);text-decoration:none}
.adres:hover{text-decoration:underline}
.leeg{padding:30px 0;color:var(--secondary-text-color)}
section{border-top:1px solid var(--divider-color);padding:20px 0}
section h2{font-size:20px;font-weight:500;margin:0 0 8px}
label{display:block;font-weight:500;margin:12px 0 4px}
textarea{width:100%}
.grid2{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,320px),1fr));gap:0 24px}
.hint{color:var(--secondary-text-color);font-size:13px;margin:2px 0}
.fout{color:var(--error-color);padding-top:10px}
#wacht{display:none;flex-direction:column;align-items:center;text-align:center;gap:14px;padding:80px 16px;color:var(--secondary-text-color)}
#wacht h2{color:var(--primary-text-color);font-size:22px;font-weight:500;margin:0}
#wacht p{margin:0;max-width:420px}
.spin{width:44px;height:44px;border-radius:50%;border:4px solid var(--divider-color);border-top-color:var(--primary-color);animation:draai 1s linear infinite}
@keyframes draai{to{transform:rotate(360deg)}}
:host(.wacht) #wacht{display:flex}
:host(.wacht) .figs,:host(.wacht) #inhoud{display:none}
#melding{display:none;padding:10px 14px;margin-top:12px;border-radius:10px;background:var(--secondary-background-color);color:var(--secondary-text-color);font-size:14px}
:host(.ververs) #melding{display:block}
</style>
<header><div class="top"><ha-menu-button></ha-menu-button><h1>Mysteryshops</h1></div>
<div class="figs"><div><b id="fPas">–</b>passend en open</div><div><b id="fOpen">–</b>open in totaal</div><div><b id="fSv">–</b>Secret View bijgewerkt</div><div><b id="fRun">–</b>mails en meldingen nagelopen</div></div>
<div class="acties"><button id="nu">Nu controleren</button><span id="nuMsg"></span></div></header>
<main>
<div id="wacht"><div class="spin"></div><h2 id="wachtTitel">Laden…</h2><p id="wachtTekst" hidden>De mysteryshops verschijnen vanzelf zodra Home Assistant klaar is. Je hoeft niets te doen.</p></div>
<div id="inhoud">
<div id="melding">Home Assistant start opnieuw op. Je ziet de laatst geladen gegevens; ze worden vanzelf ververst.</div>
<nav><button data-v="pas" aria-pressed="true">Passend</button><button data-v="open" aria-pressed="false">Alles open</button><button data-v="old" aria-pressed="false">Verlopen</button><button data-v="hid" aria-pressed="false">Verborgen</button>
<input type="search" id="q" placeholder="Zoek op plaats, klant of bureau"></nav>
<div class="chips" id="dchips"><button data-w="" aria-pressed="true">Elke dag</button><button data-w="vandaag" aria-pressed="false">Vandaag</button><button data-w="morgen" aria-pressed="false">Morgen</button><button data-w="week" aria-pressed="false">Deze week</button></div>
<div class="chips" id="chips"></div><div class="chips" id="kchips"></div>
<div class="fout" id="fout"></div>
<div id="list"><p class="leeg">Laden…</p></div>
<section><h2>Filters</h2><p class="hint">Gelden voor dit overzicht en voor de meldingen. Scheid met komma's of nieuwe regels.</p>
<div class="grid2"><div><label for="plaatsen">Plaatsen</label><textarea id="plaatsen" rows="6"></textarea></div>
<div><label for="wel">Soort shop: voorkeur</label><textarea id="wel" rows="3"></textarea><label for="niet">Soort shop: niet</label><textarea id="niet" rows="3"></textarea></div></div>
<label for="minv">Minimale vergoeding in euro (0 = maakt niet uit)</label><input type="number" id="minv" min="0" step="1" style="max-width:140px">
<div class="row"><button id="save">Filters opslaan</button><span id="msg" class="meta"></span></div></section>
</div>
</main>`;
    const r = this.shadowRoot, $ = (i) => r.getElementById(i);
    this.classList.add("wacht");
    r.querySelector("ha-menu-button").hass = this._hass;
    r.querySelector("ha-menu-button").narrow = this._narrow;
    r.querySelector("nav").addEventListener("click", (e) => { const b = e.target.closest("button[data-v]"); if (!b) return; this.view = b.dataset.v; r.querySelectorAll("nav button").forEach((x) => x.setAttribute("aria-pressed", x === b)); this.render(); });
    $("dchips").addEventListener("click", (e) => { const b = e.target.closest("button[data-w]"); if (!b) return; this.wanneer = b.dataset.w; r.querySelectorAll("#dchips button").forEach((x) => x.setAttribute("aria-pressed", x === b)); this.render(); });
    $("nu").addEventListener("click", async () => {
      const b = $("nu"); b.disabled = true; this.nuBezig = true; $("nuMsg").textContent = "Aanvragen…";
      try {
        await this._hass.callService("script", "mysteryshops_controleren", { reden: "knop Nu controleren in het paneel" });
        $("nuMsg").textContent = "Aangevraagd. Nieuwe opdrachten verschijnen binnen een paar minuten.";
      } catch (e) { $("nuMsg").textContent = "Aanvragen lukte niet: " + (e.message || e); }
      this.nuBezig = false; b.disabled = false;
    });
    $("chips").addEventListener("click", (e) => { const b = e.target.closest("button[data-b]"); if (!b) return; this.bureau = b.dataset.b; this.render(); });
    $("kchips").addEventListener("click", (e) => { const b = e.target.closest("button[data-k]"); if (!b) return; this.klant = b.dataset.k; this.render(); });
    $("q").addEventListener("input", (e) => { this.q = e.target.value.toLowerCase().trim(); this.render(); });
    $("list").addEventListener("click", (e) => { const b = e.target.closest("button[data-h]"); if (b) this.wissel(b.dataset.h, b); });
    $("save").addEventListener("click", () => this.bewaarFilters());
  }

  vulFilters() {
    const $ = (i) => this.shadowRoot.getElementById(i), f = this.filters;
    $("plaatsen").value = f.plaatsen.join(", "); $("wel").value = f.wel.join(", "); $("niet").value = f.niet.join(", "); $("minv").value = f.min;
  }

  async bewaarFilters() {
    const $ = (i) => this.shadowRoot.getElementById(i);
    const tekst = `plaatsen: ${lijstje($("plaatsen").value).join(", ")}\nwel: ${lijstje($("wel").value).join(", ")}\nniet: ${lijstje($("niet").value).join(", ")}\nmin: ${+$("minv").value || 0}`;
    $("save").disabled = true; $("msg").textContent = "";
    try {
      if (this.filterItem) await this._hass.callService("todo", "update_item", { item: this.filterItem.uid, description: tekst }, { entity_id: FILTERS });
      else await this._hass.callService("todo", "add_item", { item: "Filters", description: tekst }, { entity_id: FILTERS });
      $("msg").textContent = "Opgeslagen"; this.vulde = false; await this.laad();
    } catch (e) { $("msg").textContent = "Opslaan lukte niet"; }
    $("save").disabled = false;
  }

  async wissel(id, knop) {
    const s = this.shops().find((x) => x.id === id);
    if (!s) return;
    knop.disabled = true;
    try {
      if (s.uid) {
        await this._hass.callService("todo", "update_item", { item: s.uid, status: s.verborgen ? "needs_action" : "completed" }, { entity_id: LIJST });
      } else {
        const beschrijving = ["bureau", "klant", "plaats", "adres", "soort", "vergoeding", "link"].map((k) => `${k}: ${s[k] || ""}`).join("\n") + `\nid: ${s.id}`;
        await this._hass.callService("todo", "add_item", { item: `${s.klant} · ${s.plaats}`, description: beschrijving, ...(s.deadline ? { due_date: s.deadline } : {}) }, { entity_id: LIJST });
        await this.laad();
        const nu = this.shops().find((x) => x.id === id);
        if (nu && nu.uid) await this._hass.callService("todo", "update_item", { item: nu.uid, status: "completed" }, { entity_id: LIJST });
      }
    } catch (e) { this.fout = "Bijwerken lukte niet: " + (e.message || e); }
    await this.laad();
  }

  render() {
    const r = this.shadowRoot; if (!r || !this._hass) return;
    const $ = (i) => r.getElementById(i);
    // Nog nooit geladen en HA niet klaar: alleen de placeholder. Wel eerder geladen: oude gegevens met een melding.
    this.classList.toggle("wacht", !this.geladen);
    this.classList.toggle("ververs", !!this.wacht && !!this.geladen);
    $("wachtTitel").textContent = this.wacht ? "Home Assistant start op" : "Laden…";
    $("wachtTekst").hidden = !this.wacht;
    // Draait HA al ruim een minuut en lukt het nog steeds niet, dan is er iets anders mis: toon de fout.
    const draait = this._hass.config && this._hass.config.state === "RUNNING";
    $("wachtTekst").textContent = draait && this.pogingen > 12
      ? "Laden lukt nog niet (" + this.laatsteFout + "). Ik blijf het elke 5 seconden proberen."
      : "De mysteryshops verschijnen vanzelf zodra Home Assistant klaar is. Je hoeft niets te doen.";
    if (!this.geladen) return;
    const t = vandaag(), oud = (s) => s.deadline && s.deadline < t;
    const alle = this.shops();
    const open = alle.filter((s) => !s.verborgen && !oud(s));
    $("fPas").textContent = open.filter((s) => s.past).length;
    $("fOpen").textContent = open.length;
    const sv = this._hass.states[SV];
    const tijd = sv && sv.attributes.tijd;
    const kort = (x) => x ? new Date(x).toLocaleString("nl-NL", { weekday: "short", hour: "2-digit", minute: "2-digit" }) : "–";
    $("fRun").textContent = kort(this.laatsteRun);
    const vz = this._hass.states["input_datetime.mysteryshops_laatste_verzoek"];
    const vzTijd = vz && vz.attributes.timestamp ? vz.attributes.timestamp * 1000 : 0;
    if (!this.nuBezig) $("nuMsg").textContent = vzTijd && (!this.laatsteRun || new Date(this.laatsteRun).getTime() < vzTijd)
      ? "Controle aangevraagd om " + new Date(vzTijd).toLocaleTimeString("nl-NL", { hour: "2-digit", minute: "2-digit" }) + ", resultaat volgt binnen een paar minuten."
      : "";
    $("fSv").textContent = tijd ? new Date(tijd).toLocaleString("nl-NL", { weekday: "short", hour: "2-digit", minute: "2-digit" }) : "–";
    $("fout").textContent = this.fout || (sv && sv.attributes.fout ? "Secret View: " + sv.attributes.fout : "");
    let l = alle.filter((s) => this.view === "hid" ? s.verborgen : !s.verborgen && (this.view === "old" ? oud(s) : !oud(s) && (this.view === "open" || s.past)));
    // Datumknoppen: de opdracht moet in die periode uitgevoerd mogen worden (van t/m deadline).
    const p = periode(this.wanneer);
    if (p) l = l.filter((s) => (!s.van || String(s.van).slice(0, 10) <= p[1]) && (!s.deadline || String(s.deadline).slice(0, 10) >= p[0]));
    const bs = [...new Set(l.map((s) => s.bureau))].sort();
    if (this.bureau && !bs.includes(this.bureau)) this.bureau = "";
    $("chips").innerHTML = ["", ...bs].map((b) => `<button data-b="${esc(b)}" aria-pressed="${b === this.bureau}">${b ? esc(b) : "Alle bureaus"}</button>`).join("");
    if (this.bureau) l = l.filter((s) => s.bureau === this.bureau);
    const kc = {}; l.forEach((s) => { const k = s.klant || "Onbekend"; kc[k] = (kc[k] || 0) + 1; });
    if (this.klant && !kc[this.klant]) this.klant = "";
    const ks = Object.entries(kc).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
    $("kchips").innerHTML = [["", l.length], ...ks].map(([k, n]) => `<button data-k="${esc(k)}" aria-pressed="${k === this.klant}">${k ? esc(k) : "Alle klanten"} (${n})</button>`).join("");
    if (this.klant) l = l.filter((s) => (s.klant || "Onbekend") === this.klant);
    if (this.q) l = l.filter((s) => [s.plaats, s.klant, s.bureau, s.adres, s.soort].join(" ").toLowerCase().includes(this.q));
    l.sort((a, b) => (b.past - a.past) || (a.deadline || "9").localeCompare(b.deadline || "9") || a.plaats.localeCompare(b.plaats));
    $("list").innerHTML = l.length ? l.map((s) => `<article class="shop${s.past ? " past" : ""}${oud(s) ? " old" : ""}">
<div>${s.past ? '<span class="tag m">Past bij je filters</span>' : ""}<span class="tag">${esc(s.bureau)}</span></div>
<h3>${esc(s.plaats || "Onbekende plaats")}</h3>
<div><b>${esc(s.klant)}</b>${s.soort ? " · " + esc(s.soort) : ""}</div>
${s.adres || s.plaats ? `<a class="meta adres" href="${esc(kaart(s))}" target="_blank" rel="noopener">📍 ${esc(s.adres || s.plaats)}</a>` : ""}
<div class="meta">${s.deadline ? (s.van ? `${esc(dm(s.van))} t/m ` : "Tot ") + esc(dm(s.deadline)) : "Geen deadline bekend"}${s.vergoeding ? " · " + esc(s.vergoeding) : ""}</div>
<div class="meta">${esc(s.reden)}</div>
<div class="row">${okUrl(s.link) ? `<a class="btn" href="${esc(s.link)}" target="_blank" rel="noopener">Opdracht</a>` : ""}${s.adres || s.plaats ? `<a class="btn" href="${esc(kaart(s))}" target="_blank" rel="noopener">Kaart</a>` : ""}${okUrl(s.mail) ? `<a class="btn" href="${esc(s.mail)}" target="_blank" rel="noopener">Mail</a>` : ""}<button data-h="${esc(s.id)}">${s.verborgen ? "Terugzetten" : "Verbergen"}</button></div>
</article>`).join("") : `<p class="leeg">${this.view === "pas" ? 'Nu geen open opdrachten die bij je filters passen. Kijk bij "Alles open" voor de rest.' : "Niets te zien in deze weergave."}</p>`;
  }
}
customElements.define("mysteryshops-panel", MysteryshopsPanel);
