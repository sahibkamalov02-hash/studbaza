const form = document.getElementById("form");
const problem = document.getElementById("problem");
const button = form.querySelector("button");
const OFFLINE = "Не удалось отправить. Проверьте интернет и попробуйте ещё раз или напишите нам в Telegram.";

// сегодняшняя дата по часам посетителя
const now = new Date();
form.deadline.min = new Date(now - now.getTimezoneOffset() * 60000).toISOString().slice(0, 10);

function clearError(input) {
  input.removeAttribute("aria-invalid");
  input.removeAttribute("aria-describedby");
  document.getElementById(input.id + "-error")?.remove();
}

function showError(input, text) {
  clearError(input);
  const p = document.createElement("p");
  p.className = "error";
  p.id = input.id + "-error";
  p.textContent = text;
  input.after(p);
  input.setAttribute("aria-invalid", "true");
  input.setAttribute("aria-describedby", p.id);
}

form.addEventListener("input", (event) => clearError(event.target));

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  problem.textContent = "";
  button.disabled = true;
  button.textContent = "Отправляем…";
  try {
    const response = await fetch("/api/lead", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(Object.fromEntries(new FormData(form))),
    });
    const answer = await response.json();
    if (response.ok) {
      document.getElementById("continue").href = answer.url;
      form.hidden = true;
      const sent = document.getElementById("sent");
      sent.hidden = false;
      sent.focus();
    } else if (answer.errors) {
      for (const [name, text] of Object.entries(answer.errors)) showError(form.elements[name], text);
      form.querySelector("[aria-invalid]").focus();
    } else {
      problem.textContent = answer.message || OFFLINE;
    }
  } catch {
    problem.textContent = OFFLINE;
  } finally {
    button.disabled = false;
    button.textContent = "Оставить заявку";
  }
});
