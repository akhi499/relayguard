const $ = (s) => document.querySelector(s);
const budget = $("#budget"),
  run = $("#run"),
  dots = $("#dots"),
  bar = $("progress");
const cents = (n) => "$" + (n / 100).toFixed(2);
let timer;
function reset() {
  clearInterval(timer);
  run.disabled = false;
  bar.max = Number(budget.value);
  bar.value = 0;
  $("#spend").textContent = cents(0);
  $("#cap").textContent = "/ " + cents(bar.max);
  $("#label").textContent = bar.max + "¢";
  $("#summary").textContent = "20 requests at $0.02 each";
  dots.replaceChildren(
    ...Array.from({ length: 20 }, () => document.createElement("span")),
  );
}
budget.oninput = reset;
run.onclick = () => {
  reset();
  run.disabled = true;
  let n = 0,
    accepted = 0;
  const tick = () => {
    const ok = bar.value + 2 <= bar.max;
    dots.children[n++].className = ok ? "ok" : "stop";
    if (ok) {
      accepted++;
      bar.value += 2;
    }
    $("#spend").textContent = cents(bar.value);
    if (n === 20) {
      clearInterval(timer);
      run.disabled = false;
      $("#summary").textContent =
        accepted + " accepted · " + (20 - accepted) + " blocked";
    }
  };
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) {
    while (n < 20) tick();
  } else timer = setInterval(tick, 90);
};
$("#copy").onclick = async () => {
  try {
    await navigator.clipboard.writeText($("code").textContent);
    $("#copy").textContent = "Copied";
  } catch {
    $("#copy").textContent = "Select text";
  }
};
reset();
