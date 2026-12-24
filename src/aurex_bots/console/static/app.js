// Odświeżanie strony i podpowiedź na wykresie. Bez tego skryptu konsola działa tak samo.
"use strict";

function readChart(figure) {
  const svg = figure.querySelector("svg");
  const tooltip = figure.querySelector(".tooltip");
  const points = JSON.parse(svg.dataset.points);
  const cursor = document.createElementNS(svg.namespaceURI, "line");
  cursor.setAttribute("class", "cursor");
  cursor.setAttribute("y1", svg.dataset.top);
  cursor.setAttribute("y2", svg.dataset.bottom);
  cursor.setAttribute("visibility", "hidden");
  svg.append(cursor);
  svg.addEventListener("pointermove", (event) => {
    const box = svg.getBoundingClientRect();
    const x = ((event.clientX - box.left) / box.width) * svg.viewBox.baseVal.width;
    const near = points.reduce((a, b) => (Math.abs(b[0] - x) < Math.abs(a[0] - x) ? b : a));
    cursor.setAttribute("x1", near[0]);
    cursor.setAttribute("x2", near[0]);
    cursor.setAttribute("visibility", "visible");
    tooltip.textContent = `${near[2]}: ${near[3]}`;
    tooltip.hidden = false;
  });
  svg.addEventListener("pointerleave", () => {
    cursor.setAttribute("visibility", "hidden");
    tooltip.hidden = true;
  });
}

function wake() {
  document.querySelectorAll(".chart").forEach(readChart);
}

async function refresh() {
  const main = document.querySelector("main");
  if (document.hidden) return;
  try {
    const answer = await fetch(location.pathname, { headers: { "X-Auto-Refresh": "1" } });
    if (answer.status === 401) {
      location.assign("/login");
      return;
    }
    if (!answer.ok) throw new Error(String(answer.status));
    const page = new DOMParser().parseFromString(await answer.text(), "text/html");
    main.replaceChildren(...page.querySelector("main").childNodes);
    document.body.classList.remove("stale");
    wake();
  } catch {
    // Bez połączenia z konsolą liczby na ekranie są stare, więc je przygaszam.
    document.body.classList.add("stale");
  }
}

wake();
const every = Number(document.querySelector("main").dataset.refresh || 0);
if (every > 0) setInterval(refresh, every * 1000);
