"use strict";
const form = document.querySelector("#convert-form");
const converter = document.querySelector("#converter");
const message = document.querySelector("#message");
const csrf = form.elements.csrf.value;
const dialog = document.querySelector("#preview-dialog");
let snapshot = "";

function updateFields() {
  const html = converter.value === "html-epub";
  const image = converter.value === "jpeg-png";
  document.querySelector("#html-fields").hidden = !html;
  document.querySelector("#ebook-fields").hidden = image;
  document.querySelector("#pdf-note").hidden = converter.value !== "pdf-epub";
  form.elements.urls.disabled = !html;
  form.elements.entry.disabled = !html;
  form.elements.files.accept = html ? ".html,.htm,.zip" : image ? ".jpg,.jpeg" : ".pdf";
}
converter.addEventListener("change", updateFields);
updateFields();

async function request(url, options) {
  const response = await fetch(url, options);
  const body = await response.json();
  if (!response.ok) throw new Error(typeof body.detail === "string" ? body.detail : "Request failed.");
  return body;
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = form.querySelector("button");
  button.disabled = true;
  message.textContent = "Uploading and queueing…";
  try {
    await request("/api/batches", {method: "POST", body: new FormData(form)});
    message.textContent = "Queued. You can leave this page and return to check your results.";
    form.elements.files.value = "";
    form.elements.urls.value = "";
    await poll();
  } catch (error) {
    message.textContent = error.message;
    message.className = "error";
  } finally { button.disabled = false; }
});

function node(tag, text, className) {
  const result = document.createElement(tag);
  if (text) result.textContent = text;
  if (className) result.className = className;
  return result;
}
function link(text, url) {
  const result = node("a", text, "button");
  result.href = url;
  return result;
}
function action(text, handler) {
  const button = node("button", text);
  button.type = "button";
  button.addEventListener("click", async () => {
    button.disabled = true;
    try { await handler(); await poll(); }
    catch (error) { message.textContent = error.message; }
    finally { button.disabled = false; }
  });
  return button;
}
async function postJob(id, command, entry) {
  const body = new FormData();
  body.set("csrf", csrf);
  if (entry) body.set("entry", entry);
  return request(`/api/jobs/${id}/${command}`, {method: "POST", body});
}
async function poll() {
  try {
    const jobs = await request("/api/jobs");
    const current = JSON.stringify(jobs);
    document.querySelector("#queue-status").textContent = jobs.length ? "" : "No conversions yet.";
    if (snapshot === current) return;
    snapshot = current;
    const container = document.querySelector("#jobs");
    container.replaceChildren();
    const batches = new Set();
    for (const job of jobs) {
      const card = node("article", "", "job");
      card.append(node("h3", job.name), node("p", `${job.stage} · ${job.converter}`, "stage"));
      if (job.error) card.append(node("p", job.error, "error"));
      for (const warning of job.warnings) card.append(node("p", warning, "muted"));
      if (job.expires) card.append(node("p", `Expires ${new Date(job.expires * 1000).toLocaleString()}`, "muted"));
      if (job.state === "succeeded") {
        card.append(link(`Download ${job.format.toUpperCase()}`, `/api/jobs/${job.id}/download`));
        card.append(action("Preview", () => {
          dialog.querySelector("iframe").src = `/api/jobs/${job.id}/preview`;
          dialog.showModal();
        }));
        if (!batches.has(job.batch_id)) {
          card.append(link("Download batch ZIP", `/api/batches/${job.batch_id}/download`));
          batches.add(job.batch_id);
        }
      }
      if (["queued", "running"].includes(job.state)) {
        card.append(action("Cancel", () => postJob(job.id, "cancel")));
      } else {
        const entry = node("input");
        entry.placeholder = "ZIP entry override (optional)";
        entry.setAttribute("aria-label", "ZIP entry override for retry");
        if (job.converter === "html-epub") card.append(entry);
        card.append(action("Retry", () => postJob(job.id, "retry", entry.value)));
      }
      container.append(card);
    }
  } catch (error) {
    document.querySelector("#queue-status").textContent = `Unable to refresh queue: ${error.message}`;
  }
}
document.querySelector("#close-preview").addEventListener("click", () => {
  dialog.close();
  dialog.querySelector("iframe").removeAttribute("src");
});
poll();
setInterval(poll, 2000);
