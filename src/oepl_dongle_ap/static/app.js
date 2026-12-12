// Character counter and live preview for the note form.
(function () {
  const text = document.getElementById("text");
  const name = document.getElementById("name");
  const count = document.getElementById("count");
  const preview = document.getElementById("preview");
  if (!text || !preview) return;

  let timer = null;
  function update() {
    count.textContent = text.value.length;
    clearTimeout(timer);
    timer = setTimeout(function () {
      const q = new URLSearchParams({ text: text.value, name: name.value });
      preview.src = "/preview.png?" + q.toString();
    }, 400);
  }
  text.addEventListener("input", update);
  name.addEventListener("input", update);
})();
