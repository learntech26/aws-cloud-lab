const statusPill = s => `<span class="pill ${s === "done" ? "ok" : s === "needs_review" || s === "failed" ? "warn" : ""}">${App.esc(s)}</span>`;

async function loadSummary() {
  const s = await App.api("/summary");
  document.getElementById("stats").innerHTML = [
    ["Due in 30 days", s.dueNext30Days], ["Overdue", s.overdue], ["Open", s.openObligations],
    ["Cost next 90 days", "$" + s.costNext90Days.toFixed(2)], ["Needs review", s.needsReview],
  ].map(([k, v]) => `<div><div class="stat">${App.esc(v)}</div><div class="muted">${k}</div></div>`).join("");
}

async function loadObligations() {
  const rows = await App.api("/obligations?within_days=365");
  document.getElementById("obligations").innerHTML = rows.map(o => `
    <tr>
      <td>${App.esc(o.dueDate)}<br><span class="pill ${o.daysLeft < 0 ? "warn" : o.daysLeft <= 14 ? "warn" : ""}">
        ${o.daysLeft < 0 ? -o.daysLeft + " days overdue" : o.daysLeft + " days left"}</span></td>
      <td>${App.esc(o.title)}<br><span class="muted">${App.esc(o.kind.replace("_", " "))}</span></td>
      <td>${App.esc(o.action || "")}</td>
      <td>${o.amount != null ? App.esc(o.amount.toFixed(2) + " " + (o.currency || "")) : ""}</td>
      <td><button class="ghost" data-done="${o.id}">Done</button></td>
    </tr>`).join("") || `<tr><td colspan="5" class="muted">Nothing due. Upload a document to get started.</td></tr>`;
}

async function loadDocuments() {
  const rows = await App.api("/documents");
  document.getElementById("documents").innerHTML = rows.map(d => `
    <tr>
      <td>${App.esc(d.filename)}</td><td>${statusPill(d.status)}</td>
      <td>${App.esc(d.docType || "")}${d.provider ? "<br><span class='muted'>" + App.esc(d.provider) + "</span>" : ""}</td>
      <td>${App.esc(d.summary || d.error || "")}</td>
      <td><button class="ghost" data-del="${d.id}">Delete</button></td>
    </tr>`).join("") || `<tr><td colspan="5" class="muted">No documents yet.</td></tr>`;
  // Keep polling while something is still processing.
  if (rows.some(d => d.status === "uploaded" || d.status === "processing")) setTimeout(refresh, 3000);
}

async function refresh() {
  try { await Promise.all([loadSummary(), loadObligations(), loadDocuments()]); }
  catch (e) { App.toast(e.message, true); }
}

document.getElementById("upload").addEventListener("submit", async e => {
  e.preventDefault();
  try {
    await App.api("/documents", { method: "POST", form: new FormData(e.target) });
    e.target.reset(); App.toast("Uploaded. Processing..."); refresh();
  } catch (err) { App.toast(err.message, true); }
});

document.getElementById("manual").addEventListener("submit", async e => {
  e.preventDefault();
  const f = Object.fromEntries(new FormData(e.target));
  f.amount = f.amount ? Number(f.amount) : null;
  try { await App.api("/obligations", { method: "POST", body: f }); e.target.reset(); refresh(); }
  catch (err) { App.toast(err.message, true); }
});

document.body.addEventListener("click", async e => {
  const done = e.target.dataset.done, del = e.target.dataset.del;
  try {
    if (done) await App.api(`/obligations/${done}`, { method: "PATCH", body: { status: "done" } });
    if (del && confirm("Delete this document and its deadlines?")) await App.api(`/documents/${del}`, { method: "DELETE" });
    if (done || del) refresh();
  } catch (err) { App.toast(err.message, true); }
});

(async () => {
  await App.init();
  try { const i = await App.api("/info"); document.getElementById("env").textContent = `${i.env} · ${i.provider}`; } catch (_) {}
  refresh();
})();
