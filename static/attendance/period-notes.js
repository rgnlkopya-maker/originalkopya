"use strict";

document.querySelectorAll(".annual-period-note").forEach((form) => {
    const note = form.elements.namedItem("note");
    const color = form.elements.namedItem("color");
    const cell = form.closest("td");
    const status = form.querySelector('[role="status"]');
    const trimmed = () => note.value.trim();
    let saved = [trimmed(), color.value];
    let pending = false;
    let committedWhileSaving = false;

    async function save() {
        if (pending) {
            committedWhileSaving = true;
            return;
        }
        const next = [trimmed(), color.value];
        if (next[0].split("\n").length > 3) {
            form.dataset.error = "";
            status.textContent = "En fazla 3 satır";
            return;
        }
        if (next.every((value, i) => value === saved[i])) {
            if (form.hasAttribute("data-error")) status.textContent = "";
            form.removeAttribute("data-error");
            return;
        }
        const data = new FormData(form);
        data.set("note", next[0]);
        pending = true;
        form.removeAttribute("data-error");
        status.textContent = "Kaydediliyor…";
        try {
            const response = await fetch(form.action, {
                method: "POST",
                body: data,
                credentials: "same-origin",
                headers: {"Accept": "application/json"},
            });
            const result = await response.json();
            if (!response.ok || !result.ok) {
                throw new Error(result.message || "Kaydedilemedi");
            }
            saved = [result.note, result.color];
            cell.dataset.noteColor = result.color;
            status.textContent = "Kaydedildi";
        } catch {
            form.dataset.error = "";
            status.textContent = "Kaydedilmedi; tekrar dene";
        } finally {
            pending = false;
            if (committedWhileSaving) {
                committedWhileSaving = false;
                void save();
            }
        }
    }

    form.addEventListener("submit", (event) => {
        event.preventDefault();
        void save();
    });
    form.addEventListener("focusout", (event) => {
        if (!form.contains(event.relatedTarget)) void save();
    });
    color.addEventListener("change", () => void save());
    note.addEventListener("keydown", (event) => {
        if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
            event.preventDefault();
            void save();
        }
    });
});
