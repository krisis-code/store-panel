for (const box of document.querySelectorAll("[data-load]")) {
  fetch(box.dataset.load).then(async (answer) => {
    if (answer.status === 401 || answer.redirected) return location.reload();
    if (!answer.ok) throw new Error();
    box.innerHTML = await answer.text();
  }).catch(() => {
    box.innerHTML = '<p class="note bad">Bilgi alınamadı. Sayfayı yenile.</p>';
  });
}

document.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-copy]");
  if (!button) return;
  try {
    await navigator.clipboard.writeText(button.dataset.copy);
    button.textContent = "Kopyalandı";
  } catch {
    getSelection().selectAllChildren(button.previousElementSibling);
    button.textContent = "Seçildi, kopyala";
  }
});
