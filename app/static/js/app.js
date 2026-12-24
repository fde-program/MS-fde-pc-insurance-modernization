document.documentElement.classList.add("js");

for (const button of document.querySelectorAll("[data-disclosure-button]")) {
  const target = document.getElementById(button.dataset.disclosureButton);
  if (!target) continue;
  button.addEventListener("click", () => {
    const willOpen = !target.classList.contains("is-open");
    target.classList.toggle("is-open", willOpen);
    button.setAttribute("aria-expanded", String(willOpen));
    if (willOpen) target.querySelector('input:not([type="hidden"]), select, textarea')?.focus();
  });
}

for (const form of document.querySelectorAll("[data-progressive-form]")) {
  form.addEventListener("submit", () => {
    const submit = form.querySelector("button[type='submit']");
    if (!submit) return;
    submit.setAttribute("aria-busy", "true");
    submit.classList.add("is-loading");
    submit.disabled = true;
  });
}

// Next request: a shown text belongs to the document it was prepared for. Another choice
// hides it and says what to do; choosing the first document again brings it back.
for (const form of document.querySelectorAll("[data-next-request-choice]")) {
  const text = form.parentElement.querySelector("[data-preview-text]");
  const hint = form.parentElement.querySelector("[data-preview-hint]");
  if (!text || !hint) continue;
  form.addEventListener("change", (event) => {
    text.hidden = event.target.value !== text.dataset.previewText;
    hint.hidden = !text.hidden;
  });
}

// Next request: one submit at a time. Every button of the panel that starts a run or reviews a
// draft is disabled, not only the pressed one. The server refuses a repeat in any case.
for (const panel of document.querySelectorAll("[data-next-request]")) {
  panel.addEventListener("submit", (event) => {
    const form = event.target;
    if (!form.matches("[data-next-request-action]")) return;
    for (const button of panel.querySelectorAll("[data-next-request-action] button")) {
      button.disabled = true;
    }
    const pressed = form.querySelector("button[type='submit']");
    pressed.setAttribute("aria-busy", "true");
    pressed.classList.add("is-loading");
    const progress = form.querySelector("[data-next-request-progress]");
    if (progress) progress.hidden = false;
  });
}

// A page restored by the Back button would keep the disabled buttons and an old draft.
window.addEventListener("pageshow", (event) => {
  if (event.persisted && document.querySelector("[data-next-request-action] .is-loading")) {
    window.location.reload();
  }
});
