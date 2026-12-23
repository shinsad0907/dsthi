"use strict";

const byId = id => document.getElementById(id);
const viewer = byId("viewer");
const panel = byId("document");
const statusBox = byId("status");
const toolbar = viewer.querySelector(".toolbar");
const files = byId("files");
const sheets = byId("sheets");
const term = byId("term");
const summary = byId("match");

let endpoint, controller, data;
let zoom = 100;
let matches = [];
let current = 0;
let rowIndex = [];

function message(text, loading = false) {
  summary.hidden = true;
  summary.replaceChildren();
  statusBox.hidden = false;
  statusBox.classList.toggle("loading", loading);
  statusBox.textContent = text;
  panel.hidden = true;
}

function options(select, labels, index) {
  select.replaceChildren(...labels.map((label, i) => new Option(label, i)));
  select.selectedIndex = index;
  select.hidden = labels.length < 2;
}

function setZoom(value) {
  zoom = value;
  const pdf = data.kind === "pdf";
  const min = pdf ? 75 : 50;
  const max = pdf ? 400 : 200;
  byId("larger").disabled = zoom >= max;
  byId("smaller").disabled = zoom <= min;
  byId("scale").textContent = zoom + "%";
  const element = panel.firstElementChild;
  if (!element) return;
  if (pdf) {
    element.style.width = zoom + "%";
    element.style.maxWidth = 1250 * zoom / 100 + "px";
  } else {
    element.style.fontSize = 14 * zoom / 100 + "px";
  }
}

function normalize(text) {
  return text.toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "")
    .replace(/đ/g, "d").replace(/\s+/g, " ").trim();
}

function focusMatch(step) {
  const count = matches.length;
  summary.hidden = !count;
  summary.replaceChildren();
  byId("previous").disabled = byId("next").disabled = count < 2;
  if (count) {
    matches[current].row.classList.remove("current");
    current = (current + step + count) % count;
    const item = matches[current];
    item.row.classList.add("current");
    const cells = Array.from(item.row.cells);
    const label = document.createElement("strong");
    label.textContent = "Dòng khớp · ";
    summary.append(label, cells.map(td => td.textContent).filter(Boolean).join(" · "));
    const cell = cells.find(td => normalize(td.textContent).includes(normalize(term.value)));
    (cell || item.row.cells[0] || item.row).scrollIntoView({block:"center", inline:"nearest"});
  }
  byId("hits").textContent = !term.value.trim() ? "" : count ? (current + 1) + "/" + count : "0/0";
}

function findRows() {
  const needle = normalize(term.value);
  for (const hit of matches) hit.row.classList.remove("found", "current");
  matches = needle ? rowIndex.filter(item => item.text.includes(needle)) : [];
  current = 0;
  for (const hit of matches) hit.row.classList.add("found");
  focusMatch(0);
}

function showSheet() {
  const sheet = data.sheets[sheets.selectedIndex];
  const table = document.createElement("table");
  table.setAttribute("aria-label", sheet.name);
  const body = table.createTBody();
  const cols = sheet.rows[0]?.length || 0;
  const widths = Array(cols).fill(4);
  const spans = new Map();
  for (const [r, c, height, width] of sheet.spans) {
    for (let i = r; i < r + height; ++i) {
      for (let j = c; j < c + width; ++j) spans.set(i * cols + j, null);
    }
    spans.set(r * cols + c, {height, width});
  }
  rowIndex = [];
  sheet.rows.forEach((values, r) => {
    const row = body.insertRow();
    const text = normalize(values.join(" "));
    rowIndex.push({row, text});
    if (/^(stt\b|thoi gian|so thu tu|ngay thi|phong thi)/.test(text)) row.className = "heading";
    values.forEach((value, c) => {
      const span = spans.get(r * cols + c);
      if (span === null) return;
      const cell = row.insertCell();
      cell.textContent = value;
      if (span) {
        cell.rowSpan = span.height;
        cell.colSpan = span.width;
      }
      if (!span || span.width === 1) {
        widths[c] = Math.max(widths[c], Math.min(35, value.length + 3));
      }
    });
  });
  const group = document.createElement("colgroup");
  for (const width of widths) {
    const col = document.createElement("col");
    col.style.width = width + "ch";
    group.append(col);
  }
  table.prepend(group);
  table.style.tableLayout = "fixed";
  table.style.width = widths.reduce((sum, width) => sum + width, 0) + "ch";
  panel.replaceChildren(table);
  panel.scrollTo(0, 0);
  if (!rowIndex.some(item => item.text)) {
    message("Trang tính này không có dữ liệu hiển thị.");
    return;
  }
  statusBox.hidden = true;
  panel.hidden = false;
  setZoom(zoom);
  findRows();
}

async function load(file = 0, page = 1) {
  controller?.abort();
  controller = new AbortController();
  const {signal} = controller;
  message("Đang mở danh sách thi…", true);
  toolbar.hidden = true;
  panel.replaceChildren();
  rowIndex = [];
  matches = [];
  data = null;
  try {
    const response = await fetch(endpoint + "?file=" + file + "&page=" + page, {signal});
    const result = await response.json();
    if (signal.aborted) return;
    data = result;
    options(files, (data.files || []).map(f => f.name), file);
    byId("format").textContent = "";
    sheets.hidden = byId("finder").hidden = byId("paging").hidden = byId("zoom").hidden = true;
    toolbar.hidden = files.hidden;
    if (!response.ok || data.error) throw new Error(data.error || "Không thể xem tệp này.");
    toolbar.hidden = false;
    byId("zoom").hidden = false;
    if (data.kind === "pdf") {
      byId("format").textContent = "PDF";
      byId("paging").hidden = false;
      byId("position").textContent = page + " / " + data.pages;
      byId("back").disabled = page <= 1;
      byId("forward").disabled = page >= data.pages;
      const image = new Image();
      image.alt = "Danh sách thi, trang " + page + " trên " + data.pages;
      image.src = "data:image/png;base64," + data.image;
      panel.replaceChildren(image);
      panel.hidden = false;
      statusBox.hidden = true;
      setZoom(zoom);
      panel.scrollTo(0, 0);
    } else {
      byId("format").textContent = "Excel";
      options(sheets, data.sheets.map(s => s.name), 0);
      byId("finder").hidden = false;
      showSheet();
    }
  } catch (err) {
    if (signal.aborted) return;
    message(data?.error || "Không mở được danh sách. Hãy thử lại hoặc xem thông báo gốc.");
    const retry = document.createElement("button");
    retry.className = "primary";
    retry.textContent = "Thử lại";
    retry.onclick = () => load(file, page);
    statusBox.append(retry);
  }
}

for (const button of document.querySelectorAll(".open")) {
  button.addEventListener("click", () => {
    endpoint = button.dataset.api;
    byId("title").textContent = button.dataset.title;
    byId("original").href = button.nextElementSibling.href;
    viewer.showModal();
    zoom = 100;
    term.value = "";
    load();
  });
}

files.onchange = () => {
  term.value = "";
  zoom = 100;
  load(files.selectedIndex);
};
sheets.onchange = showSheet;
term.oninput = findRows;
term.onkeydown = event => {
  if (event.key === "Enter") focusMatch(event.shiftKey ? -1 : 1);
};
byId("previous").onclick = () => focusMatch(-1);
byId("next").onclick = () => focusMatch(1);
byId("back").onclick = () => load(files.selectedIndex, data.page - 1);
byId("forward").onclick = () => load(files.selectedIndex, data.page + 1);
byId("smaller").onclick = () => setZoom(zoom - 25);
byId("larger").onclick = () => setZoom(zoom + 25);
byId("scale").onclick = () => setZoom(100);
byId("dismiss").onclick = () => viewer.close();
viewer.onclick = event => {
  if (event.target === viewer) {
    const rect = viewer.getBoundingClientRect();
    if (event.clientX < rect.left || event.clientX > rect.right ||
        event.clientY < rect.top || event.clientY > rect.bottom) viewer.close();
  }
};
viewer.onclose = () => {
  controller?.abort();
  panel.replaceChildren();
  summary.replaceChildren();
  rowIndex = [];
  matches = [];
  term.value = "";
  data = null;
};
