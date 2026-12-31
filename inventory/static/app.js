// Small conveniences only. Every form still works if this file fails to load.
const $ = (selector) => document.querySelector(selector);

// Ask before removing something, and stop accidental double taps on Save.
document.addEventListener("submit", (event) => {
  const form = event.target;
  if (form.dataset.confirm && !confirm(form.dataset.confirm)) return event.preventDefault();
  if (form.method === "post") {
    // Disable after the browser has read the form, so the button's value is still sent.
    setTimeout(() => form.querySelectorAll("button").forEach((b) => (b.disabled = true)));
  }
});
// Coming back with the Back button should leave the form usable.
addEventListener("pageshow", () => document.querySelectorAll("button:disabled").forEach((b) => (b.disabled = false)));

// Add page: show the cost box only for purchases, and work out the total.
const receive = $("#receive-form");
if (receive) {
  const update = () => {
    const purchase = receive.elements.kind.value === "purchase";
    $("#cost").hidden = !purchase;
    receive.elements.cost.required = purchase;
    const unit = $("#receive-form [name=item]").selectedOptions[0]?.dataset.unit || "";
    $("#unit").textContent = unit && ` (${unit})`;
    const read = (name) => Number(receive.elements[name].value.replaceAll(",", ""));
    const total = read("packs") * read("quantity");
    $("#total").textContent = total > 0 ? `Total: ${total.toLocaleString("en-US", { maximumFractionDigits: 3 })} ${unit}` : "";
  };
  receive.addEventListener("input", update);
  update();
}

// Count page: search, progress, and a draft kept on this phone until it is saved.
const count = $("#count-form");
if (count) {
  const rows = [...document.querySelectorAll(".count-row")];
  const progress = () => {
    const done = rows.filter((row) => row.querySelector("input").value.trim()).length;
    $("#progress").textContent = `${done} of ${rows.length} counted`;
  };
  $("#find").addEventListener("input", (event) => {
    const words = event.target.value.toLowerCase().split(/\s+/);
    rows.forEach((row) => (row.hidden = !words.every((word) => row.dataset.name.includes(word))));
    document.querySelectorAll(".count-group").forEach((g) => (g.hidden = !g.querySelector(".count-row:not([hidden])")));
  });
  $("#find").addEventListener("keydown", (event) => event.key === "Enter" && event.preventDefault());

  // The phone keyboard's Enter key moves to the next item, so it can't save half a count.
  rows.forEach((row) => row.addEventListener("keydown", (event) => {
    if (event.key !== "Enter") return;
    event.preventDefault();
    const visible = rows.filter((r) => !r.hidden);
    visible[visible.indexOf(row) + 1]?.querySelector("input").focus();
  }));

  const key = count.dataset.draft;
  const saved = (element) => element.name && element.name !== "csrf_token";
  if (key) {
    try {
      const draft = JSON.parse(localStorage.getItem(key));
      if (draft) {
        let restored = false;
        for (const element of count.elements) {
          if (!saved(element) || !(element.name in draft)) continue;
          if (element.name !== "token" && element.value !== draft[element.name]) restored = true;
          element.value = draft[element.name];
        }
        $("#draft-note").hidden = !restored;
      }
    } catch { /* storage is unavailable or unreadable: carry on without a draft */ }
    $("#draft-clear").addEventListener("click", () => {
      try { localStorage.removeItem(key); } catch { /* nothing to clear */ }
      location.href = location.pathname;
    });
  }
  count.addEventListener("input", (event) => {
    progress();
    if (!key || event.target.id === "find") return;
    const draft = {};
    for (const element of count.elements) if (saved(element)) draft[element.name] = element.value;
    try { localStorage.setItem(key, JSON.stringify(draft)); } catch { /* private browsing */ }
  });
  progress();
}
const finished = $("[data-clear-draft]");
if (finished) try { localStorage.removeItem(finished.dataset.clearDraft); } catch { /* nothing to clear */ }

// Reports: show the date boxes only for custom dates.
const report = $("#report-form");
if (report) {
  const range = report.elements.range; // the "Stock on a date" report has a single date instead
  const update = () => document.querySelectorAll(".custom").forEach((el) => (el.hidden = range.value !== "custom"));
  report.addEventListener("change", update);
  update();
}

// Reports: show the stock on the day under the pointer.
const line = $("#line svg");
if (line) {
  const points = [...line.querySelectorAll("desc")].map((el) => ({ x: Number(el.dataset.x), text: el.textContent }));
  const show = (event) => {
    const box = line.getBoundingClientRect();
    const x = ((event.clientX - box.left) / box.width) * 100;
    const nearest = points.reduce((a, b) => (Math.abs(b.x - x) < Math.abs(a.x - x) ? b : a));
    $(".cursor").setAttribute("d", `M${nearest.x} 0V100`);
    $("#readout").textContent = nearest.text;
  };
  line.addEventListener("pointermove", show);
  line.addEventListener("pointerdown", show);
}

// Current Stock: open or close every category at once.
const toggle = $("#toggle-all");
if (toggle) {
  const groups = [...document.querySelectorAll(".accordion")];
  const allOpen = () => groups.every((group) => group.open);
  const label = () => (toggle.textContent = allOpen() ? "Close all" : "Open all");
  toggle.hidden = false;
  toggle.addEventListener("click", () => {
    const open = !allOpen();
    groups.forEach((group) => (group.open = open));
  });
  groups.forEach((group) => group.addEventListener("toggle", label));
}

// Devotee count: show what is already saved for the chosen date and session.
const visitor = $("#visitor-form");
if (visitor) {
  const { date, session, seen, note, count: people } = visitor.elements;
  const save = visitor.querySelector("button");
  let filled = null; // a note we copied from a saved count, so it doesn't follow to another date
  const check = async () => {
    const chosen = `${date.value} ${session.value}`;
    let saved = null;
    if (date.value && session.value) {
      const query = new URLSearchParams({ date: date.value, session: session.value });
      try {
        const response = await fetch(`${visitor.dataset.savedUrl}?${query}`);
        if (response.ok && !response.redirected) saved = await response.json();
      } catch { return; /* offline: the server checks again when saving */ }
    }
    if (chosen !== `${date.value} ${session.value}`) return; // they changed it while we were waiting
    seen.value = saved ? saved.count : "";
    $("#already").hidden = !saved;
    people.disabled = note.disabled = save.disabled = Boolean(saved?.locked);
    if (note.value === filled) note.value = "";
    filled = null;
    if (saved) {
      $("#already").textContent = `Already saved: ${saved.count.toLocaleString("en-US")} devotees, entered by ${saved.by}. ${saved.locked ? "Only they or an admin can change it." : "Saving will replace it."}`;
      if (!note.value && !saved.locked) note.value = filled = saved.note;
    }
  };
  date.addEventListener("change", check);
  session.forEach((radio) => radio.addEventListener("change", check));
  check();
}

// Devotee trends: show the right date boxes, start at the newest bars, and read out the one touched.
const trend = $("#trend-form");
if (trend) {
  const update = () => document.querySelectorAll("[data-view]").forEach((el) => (el.hidden = el.dataset.view !== trend.elements.view.value));
  trend.addEventListener("change", update);
  update();
}
const columns = $("#columns");
if (columns) {
  columns.scrollLeft = columns.scrollWidth;
  const pick = (event) => {
    const column = event.target.closest(".column");
    if (!column) return;
    columns.querySelector(".picked")?.classList.remove("picked");
    column.classList.add("picked");
    $("#columns-readout").textContent = column.dataset.text;
  };
  columns.addEventListener("pointerover", pick);
  columns.addEventListener("click", pick);
}
